"""Run the same public contracts against each installed engine, offline."""

import asyncio
from contextlib import nullcontext
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree

if find_spec("wavefront") is None:
    import wavefront_engine as engine
    control_spec = find_spec("govee_h6870_control")
    if control_spec is None or control_spec.origin is None:
        SceneCatalog = None
    else:
        from govee_h6870_control import SceneCatalog
    from wavefront_engine.engine.inventory import read_inventory
    from wavefront_engine.outputs import VirtualDriver
    from wavefront_rendering.audio_features import AudioState
    from wavefront_rendering.geometry import generate_cone_spiral
    from wavefront_rendering.spatial import STREAM_EFFECTS
else:
    from wavefront import engine
    from wavefront.engine.inventory import read_inventory
    from wavefront.outputs import VirtualDriver
    from wavefront.protocol import SceneCatalog
    from wavefront.rendering.audio_features import AudioState
    from wavefront.rendering.geometry import generate_cone_spiral
    from wavefront.rendering.spatial import STREAM_EFFECTS


class TestEngineConsumer(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = engine.RuntimeConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())),
            auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 12}],
        )

    def test_display_layouts_require_one_valid_position_per_pixel(self):
        xyz = [[0, 0, 0.5]]
        layout = engine.DisplayLayout("point", xyz)
        xyz[0][0] = 1
        self.assertEqual(layout.points, ((0, 0, 0.5),))
        with self.assertRaises(ValueError):
            engine.DeviceCapabilities(2, display_layout=layout)
        for kind, points in (("tree", xyz), ("point", xyz * 2), ("area", []), ("strip", [(0, 1)]),
                             ("area", [(True, 0, 0)]), ("area", [(0, 0, -1)]),
                             ("area", [(float("nan"), 0, 1)]), ("area", [(0, float("inf"), 1)])):
            with self.subTest(kind=kind, points=points), self.assertRaises(ValueError):
                engine.DisplayLayout(kind, points)

    def test_display_bindings_are_immutable_distinct_and_complete(self):
        points = [(0, 0, 0.5)] * 2
        ids, labels = ["a", "b"], ["Desk", "Desk"]
        layout = engine.DisplayLayout("area", points, ids, labels)
        ids.clear()
        labels.clear()
        self.assertEqual(layout.output_ids, ("a", "b"))
        self.assertEqual(layout.labels, ("Desk", "Desk"))
        for bad in (["a"], ["a", "a"], ["a", None], ["a", " "], "ab"):
            with self.subTest(ids=bad), self.assertRaises(ValueError):
                engine.DisplayLayout("area", points, bad)

    async def test_named_displays_route_selected_outputs_across_devices(self):
        self.config.devices.append({"driver": "virtual", "device_id": "wall", "pixel_count": 3})
        async with engine.EngineRuntime(self.config) as runtime:
            catalog = await runtime.display_catalog()
            desk, wall = catalog["devices"]
            self.assertEqual((desk["id"], catalog["displays"]), ("device:desk", []))
            self.assertEqual(read_inventory(self.config.data_dir).displays, [])
            strip = dict(name="Edges", kind="strip", points=[[1, 0, 0], [-1.08, 0, 1]],
                         outputs=[wall["outputs"][1], desk["outputs"][0]])
            saved = await runtime.save_display(strip, revision=catalog["revision"])
            key = saved["display_id"]
            light = dict(name="Lamp", kind="point", points=[[0, 0, 0.2]], outputs=wall["outputs"][:1])
            second = await runtime.save_display(light, revision=saved["revision"])
            plan = await runtime.compile_displays([key, second["display_id"]])
            self.assertIsInstance(plan, engine.DisplayPlan)
            self.assertEqual(plan.points[plan.spans[0][1]], ((1, 0, 0), (-1.08, 0, 1)))
            red, green, blue, unassigned = (255, 0, 0), (0, 255, 0), (0, 0, 255), (4, 5, 6)
            buffers = {"wall": [unassigned] * 3, "desk": [unassigned] * 11}
            with self.assertRaises(ValueError):
                plan.scatter([red, green, blue], buffers)
            self.assertEqual(buffers["wall"], [unassigned] * 3)
            buffers["desk"].append(unassigned)
            plan.scatter([red, green, blue], buffers)
            self.assertEqual(buffers["wall"], [blue, red, unassigned])
            self.assertEqual(buffers["desk"], [green] + [unassigned] * 11)
            self.assertEqual(await runtime.devices["wall"].virtual_frame(), ((0, 0, 0),) * 3)
            for ids in ([], [key, key], [key, "device:wall"]):
                with self.assertRaises(ValueError):
                    await runtime.compile_displays(ids)
            await runtime.devices["desk"].update_config({"reverse": True})
            updated = await runtime.compile_displays([key])
            updated.scatter([red, blue], buffers)
            self.assertEqual(buffers["desk"][-1], blue)
            self.assertNotEqual(plan.revision, updated.revision)
            self.assertEqual(plan.points[:2], updated.points)
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.delete_display(key, revision=second["revision"])
            await runtime.devices["desk"].remove()
            missing = await runtime.display_catalog()
            self.assertEqual(missing["displays"][0]["missing"], [1])
            with self.assertRaisesRegex(ValueError, "Missing output"):
                await runtime.compile_displays([key])
            await runtime.delete_display(key, revision=missing["revision"])
            self.assertIn("wall", runtime.devices)

    async def test_display_handle_uses_exact_registration_for_controls_and_calibration(self):
        async with engine.EngineRuntime(self.config) as runtime:
            device = runtime.display_target("device:desk")
            self.assertEqual(device, runtime.devices["desk"])
            # A device and an assembly can share the same local ID.
            created = await runtime.assemble_display(local_id="desk", name="Tree", member_ids=["desk"])
            key = created.display_id
            tree = runtime.display_target(key)
            self.assertEqual(tree, created)
            self.assertNotEqual(tree, device)
            self.assertEqual(list(runtime.manager.displays), [key])
            self.assertEqual(runtime.live_displays[key], tree)
            self.assertEqual((await tree.map_info())["member_ids"], ["desk"])
            await tree.command({"rgb": [12, 34, 56]})
            self.assertEqual((await device.snapshot())["rgb"], [12, 34, 56])
            for bad in ("desk", "device:", "space:desk", "missing", None):
                with self.assertRaises(KeyError):
                    runtime.display_target(bad)
            await created.remove()
            self.assertFalse(runtime.manager.displays)
            replacement = await runtime.assemble_display(local_id="desk", name="Other", member_ids=["desk"])
            self.assertEqual(replacement.display_id, key)
            with self.assertRaises(KeyError):
                await tree.map_info()
            with self.assertRaises(KeyError):
                await tree.command({"on": False})
            self.assertEqual(runtime.display_target(key), replacement)

    async def test_assembly_routes_unnamed_channels_without_creating_persistent_output_ids(self):
        registry = engine.DriverRegistry(builtins=("virtual",))
        registry.register("panel", lambda config: VirtualDriver(2))
        self.config.devices.append({"driver": "panel", "device_id": "panel"})
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            spec = dict(device_ids=["panel", "desk"], arrangement="interleaved")
            result = await runtime.save_display(dict(name="Tree", assembly=spec),
                                                revision=(await runtime.display_catalog())["revision"])
            key = result["display_id"]
            item, = [i for i in result["items"] if i["id"] == key]
            self.assertEqual(item["device_ids"], ["panel", "desk"])
            self.assertTrue(item["complete"])
            self.assertEqual(result["displays"][0]["outputs"], [])
            self.assertEqual(result["devices"][1]["outputs"], [])
            self.assertNotIn("slot:", json.dumps(result))
            self.assertNotIn("slot:", json.dumps(read_inventory(self.config.data_dir).displays))
            for member in ("device:panel", "device:desk"):
                self.assertIn(member, item["conflicts"])
                with self.assertRaisesRegex(ValueError, "assigned to both"):
                    await runtime.compile_displays([member, key])
            with self.assertRaisesRegex(ValueError, "Invalid output ID"):
                await runtime.save_display(dict(name="Pixel", kind="point", outputs=["slot:panel:0"],
                                                points=[[0, 0, 0]]), revision=result["revision"])
            plan = await runtime.compile_displays([key])
            frames = {"panel": [None] * 2, "desk": [None] * 12}
            plan.scatter([(i, 0, 0) for i in range(14)], frames)
            self.assertEqual(frames["panel"], [(0, 0, 0), (2, 0, 0)])
            self.assertEqual([rgb[0] for rgb in frames["desk"]], [1, 3, *range(4, 14)])
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            self.assertEqual((await runtime.compile_displays([key])).routes, plan.routes)

    async def test_whole_device_display_keeps_its_identity_across_live_edits_and_restart(self):
        self.config.devices.extend({"driver": "virtual", "device_id": k, "pixel_count": 2}
                                   for k in ("star", "path"))
        assembly = dict(device_ids=["desk", "star"], arrangement="interleaved", offsets={})
        async with engine.EngineRuntime(self.config) as runtime:
            catalog = await runtime.save_display(dict(name="Tree", assembly=assembly),
                                                 revision=(await runtime.display_catalog())["revision"])
            key = catalog["display_id"]
            item, = [i for i in catalog["items"] if i["id"] == key]
            self.assertEqual(item["assembly"], assembly)
            self.assertEqual(runtime.display_target(key).display_id, key)
            self.assertTrue(item["primary"])
            self.assertFalse(item["has_joint_camera_map"])
            stored, = read_inventory(self.config.data_dir).displays
            self.assertEqual(stored["device_ids"], assembly["device_ids"])
            self.assertNotIn("outputs", stored)
            handle = runtime.display_target(key)
            self.assertEqual(key, "display:" + handle.id)
            space = await runtime.save_space(dict(name="Yard", display_ids=[key, "device:path"]),
                                             revision=(await runtime.space_catalog())["revision"])
            await handle.update_config({"name": "New name"})
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.delete_display(key, revision=catalog["revision"])
            catalog = await runtime.display_catalog()
            assembly.update(device_ids=["star", "desk"], arrangement="side_by_side", offsets={"desk": [1, 0, 0]})
            edit = await runtime.save_display(dict(name="Evergreen", assembly=assembly), display_id=key,
                                              revision=catalog["revision"])
            self.assertEqual(edit["display_id"], key)
            self.assertEqual((await handle.snapshot())["member_ids"], ["star", "desk"])
            plan = await runtime.compile_space(space["space_id"])
            edit["items"][-1]["assembly"]["offsets"]["desk"][0] = 9
        async with engine.EngineRuntime(self.config) as runtime:
            restored = await runtime.compile_space(space["space_id"])
            self.assertEqual((plan.routes, plan.points), (restored.routes, restored.points))
            target, = [t for t in (await runtime.music_catalog())["targets"] if t["id"] == key]
            self.assertEqual((target["name"], target["kind"]), ("Evergreen", "display"))
            catalog = await runtime.display_catalog()
            self.assertEqual(catalog["items"][-1]["assembly"], assembly)
            deleted = await runtime.delete_display(key, revision=catalog["revision"])
            self.assertEqual(set(runtime.live_displays), {"device:" + key for key in runtime.devices})
            self.assertEqual(len(deleted["devices"]), 3)
            again = await runtime.save_display(dict(name="Evergreen", assembly=assembly), revision=deleted["revision"])
            self.assertNotEqual(again["display_id"], key)
            self.assertTrue((await runtime.space_catalog())["spaces"][0]["issue"])

    async def test_whole_device_display_detaches_catalog_preserves_offsets_and_orders_edit_errors(self):
        self.config.devices.append({"driver": "virtual", "device_id": "star", "pixel_count": 2})
        async with engine.EngineRuntime(self.config) as runtime:
            initial = await runtime.display_catalog()
            assembly = {"device_ids": ["desk", "star"], "arrangement": "side_by_side", "offsets": {"desk": [1, 0, 0]}}
            created = await runtime.save_display({"name": "Tree", "assembly": assembly}, revision=initial["revision"])
            assembled_id = created["display_id"]
            item, = [row for row in created["items"] if row["id"] == assembled_id]
            display, = created["displays"]
            expected = {"device_ids": ["desk", "star"], "arrangement": "side_by_side", "offsets": {"desk": [1.0, 0.0, 0.0]}}
            self.assertEqual(item["assembly"], expected)
            self.assertEqual(display["assembly"], expected)
            item["assembly"]["device_ids"].append("extra")
            item["assembly"]["arrangement"] = "stacked"
            item["assembly"]["offsets"]["desk"][0] = 9.0
            item["assembly"]["offsets"]["star"] = [2.0, 2.0, 2.0]
            self.assertEqual(display["assembly"], expected)

            preserved = await runtime.save_display(
                {"name": "Pine", "assembly": {"device_ids": ["desk", "star"]}},
                display_id=assembled_id,
                revision=created["revision"],
            )
            self.assertEqual(preserved["displays"][0]["assembly"], expected)
            cleared = await runtime.save_display(
                {"name": "Pine", "assembly": {"device_ids": ["desk", "star"], "offsets": {}}},
                display_id=assembled_id,
                revision=preserved["revision"],
            )
            self.assertEqual(cleared["displays"][0]["assembly"]["offsets"], {})

            fixed = await runtime.save_display(
                {"name": "Tip", "kind": "point", "points": [[0, 0, 0]], "outputs": initial["devices"][1]["outputs"][:1]},
                revision=cleared["revision"],
            )
            fixed_id = fixed["display_id"]
            payload = {"name": "Replacement", "assembly": {"device_ids": ["desk"]}}
            for target_id in ("device:desk", "unknown", fixed_id):
                with self.subTest(stale_target=target_id), self.assertRaises(engine.LayoutConflictError):
                    await runtime.save_display(payload, display_id=target_id, revision=cleared["revision"])
            for target_id in ("device:desk", "unknown"):
                with self.subTest(missing_target=target_id), self.assertRaises(KeyError):
                    await runtime.save_display(payload, display_id=target_id, revision=fixed["revision"])
            with self.assertRaisesRegex(ValueError, "fixed layout"):
                await runtime.save_display(payload, display_id=fixed_id, revision=fixed["revision"])
            for target_id in (None, fixed_id, assembled_id):
                for bad_values in (123, "assembly"):
                    with self.subTest(target_id=target_id, bad_values=bad_values), self.assertRaises(ValueError):
                        runtime._displays.edit(fixed["revision"], target_id, bad_values)

    async def test_display_list_is_shared_by_spaces_and_music_and_preserves_alternate_geometry(self):
        self.config.devices.extend({"driver": "virtual", "device_id": key, "pixel_count": n}
                                   for key, n in (("other", 3), ("area", 10)))
        async with engine.EngineRuntime(self.config) as runtime:
            display = await runtime.assemble_display(name="Tree", member_ids=["desk", "other"])
            catalog = await runtime.display_catalog()
            tree, = catalog["displays"]
            saved = await runtime.save_display(dict(name="Older map", kind="cloud", outputs=tree["outputs"][::-1],
                                                    points=tree["points"][::-1]), revision=catalog["revision"])
            copy = saved["display_id"]
            items = {d["id"]: d for d in saved["items"]}
            self.assertEqual(items[tree["id"]]["device_ids"], ["desk", "other"])
            self.assertEqual(items[copy]["source"], "saved")
            self.assertEqual(items[copy]["device_ids"], ["other", "desk"])
            self.assertTrue(items[copy]["complete"])
            self.assertEqual({k for k, d in items.items() if d["primary"]}, {tree["id"], "device:area"})
            self.assertEqual(set(items[tree["id"]]["conflicts"]), {"device:other", "device:desk", copy})
            spaces = await runtime.space_catalog()
            self.assertEqual(spaces["displays"], saved["items"])
            music = await runtime.music_catalog()
            self.assertEqual({r["id"] for r in music["targets"] if r["default_enabled"]},
                             {tree["id"], "device:area"})
            test = await runtime.save_space(dict(name="Test", display_ids=[copy, "device:area"]),
                                            revision=spaces["revision"])
            before = await runtime.compile_space(test["space_id"])
            await display.remove()
            after = await runtime.compile_space(test["space_id"])
            self.assertEqual((before.routes, before.points), (after.routes, after.points))
            self.assertEqual(after.spans[0][0], copy)
            primary = {d["id"] for d in (await runtime.display_catalog())["items"] if d["primary"]}
            self.assertEqual(primary, {copy, "device:area"})

    async def test_partial_or_missing_display_never_hides_the_whole_device(self):
        async with engine.EngineRuntime(self.config) as runtime:
            catalog = await runtime.display_catalog()
            outputs = catalog["devices"][0]["outputs"]
            saved = await runtime.save_display(dict(name="Tip", kind="point", outputs=outputs[:1],
                                                    points=[[0, 0, 0]]), revision=catalog["revision"])
            device, tip = saved["items"]
            self.assertTrue(device["primary"] and device["complete"])
            self.assertTrue(tip["primary"])
            self.assertFalse(tip["complete"])
            self.assertEqual(tip["conflicts"], [device["id"]])
            await runtime.devices["desk"].remove()
            missing, = (await runtime.display_catalog())["items"]
            self.assertEqual(missing["missing"], 1)
            self.assertFalse(missing["complete"])
            self.assertEqual(missing["device_ids"], [])

    async def test_spaces_keep_ordered_references_and_do_not_claim_light_outputs(self):
        self.config.devices.append({"driver": "virtual", "device_id": "wall", "pixel_count": 3})
        async with engine.EngineRuntime(self.config) as runtime:
            first = await runtime.space_catalog()
            self.assertEqual(read_inventory(self.config.data_dir).spaces, [])
            desk, wall = first["displays"]
            self.assertTrue(desk["automatic"])
            values = {"name": "Front yard", "display_ids": [wall["id"], desk["id"]]}
            saved = await runtime.save_space(values, revision=first["revision"])
            key = saved["space_id"]
            saved["spaces"][0]["display_ids"].clear()
            self.assertEqual((await runtime.space_catalog())["spaces"][0]["display_ids"], values["display_ids"])
            self.assertEqual(read_inventory(self.config.data_dir).displays, [])
            self.assertEqual(await runtime.devices["wall"].virtual_frame(), ((0, 0, 0),) * 3)

        async with engine.EngineRuntime(self.config) as runtime:
            current = await runtime.space_catalog()
            self.assertEqual(current["spaces"][0]["id"], key)
            self.assertEqual(current["spaces"][0]["display_ids"], values["display_ids"])
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.delete_space(key, revision=saved["revision"])
            display = await runtime.display_catalog()
            lamp = await runtime.save_display({
                "name": "Lamp", "kind": "point", "points": [[0, 0, 0.7]],
                "outputs": display["devices"][1]["outputs"][:1],
            }, revision=display["revision"])
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.save_space(values, revision=current["revision"])
            current = await runtime.space_catalog()
            self.assertEqual(current["displays"][1]["conflicts"], [lamp["display_id"]])
            with self.assertRaisesRegex(ValueError, "assigned"):
                await runtime.save_space(dict(name="Overlap", display_ids=[wall["id"], lamp["display_id"]]),
                                         revision=current["revision"])
            other = await runtime.save_space(dict(name="Porch", display_ids=[lamp["display_id"], desk["id"]]),
                                             revision=current["revision"])
            await runtime.delete_display(lamp["display_id"], revision=lamp["revision"])
            updated = await runtime.space_catalog()
            self.assertIsNone(updated["spaces"][0]["issue"])
            self.assertIn("unavailable", updated["spaces"][1]["issue"])
            repaired = await runtime.save_space(values, space_id=other["space_id"], revision=updated["revision"])
            self.assertIsNone(repaired["spaces"][1]["issue"])
            await runtime.devices["wall"].remove()
            self.assertTrue(all(row["issue"] for row in (await runtime.space_catalog())["spaces"]))

    async def test_metric_preview_keeps_local_geometry_and_routes_across_restart(self):
        self.config.devices.append({"driver": "virtual", "device_id": "wall", "pixel_count": 1})
        async with engine.EngineRuntime(self.config) as runtime:
            display = await runtime.display_catalog()
            saved = await runtime.save_display(dict(name="Arch", kind="strip", points=[[-1, 0, 0], [1, 0, 1]],
                                                    outputs=display["devices"][0]["outputs"][:2]),
                                               revision=display["revision"])
            key = saved["display_id"]
            ids = [key, "device:wall"]
            revision = (await runtime.space_catalog())["revision"]
            defaults = await runtime.compile_space({"display_ids": ids}, revision=revision)
            self.assertIsInstance(defaults, engine.SpacePlan)
            self.assertEqual(read_inventory(self.config.data_dir).spaces, [])
            self.assertLess(defaults.points[0][0], defaults.points[-1][0])
            draft = dict(display_ids=ids, placements={
                key: {"position": [0, 0, 0.5], "rotation": [0, 0, 90], "scale": [2, 1, 3]},
                "device:wall": {"position": [1, 2, 1]},
            })
            plan = await runtime.compile_space(draft, revision=revision)
            self.assertEqual(plan.routes, defaults.routes)
            self.assertEqual(plan.points[2], (1, 2, 1))
            self.assertEqual(plan.points[0][1:], (-2, 0.5))
            self.assertEqual(plan.points[1][1:], (2, 3.5))
            self.assertEqual(read_inventory(self.config.data_dir).spaces, [])
            result = await runtime.save_space(dict(draft, name="Yard"), revision=revision)
            sid = result["space_id"]
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.compile_space(draft, revision=revision)
            self.assertEqual((await runtime.compile_space(sid)).points, plan.points)
            reordered = await runtime.save_space(dict(name="Front yard", display_ids=ids[::-1]),
                                                 revision=result["revision"], space_id=sid)
            self.assertEqual((await runtime.compile_space(sid)).points[0], plan.points[2])
            self.assertEqual((await runtime.compile_displays([key])).points, ((-1, 0, 0), (1, 0, 1)))
            self.assertEqual((await runtime.display_catalog())["revision"], saved["revision"])

        async with engine.EngineRuntime(self.config) as runtime:
            restored = await runtime.compile_space(sid)
            self.assertEqual(restored.points, (plan.points[2], *plan.points[:2]))
            await runtime.save_space(dict(name="Yard", display_ids=ids, placements={}),
                                     revision=restored.revision, space_id=reordered["space_id"])
            self.assertEqual((await runtime.compile_space(sid)).points, defaults.points)

    async def test_bad_transforms_cannot_be_saved_or_previewed(self):
        self.config.devices.append({"driver": "virtual", "device_id": "wall", "pixel_count": 1})
        async with engine.EngineRuntime(self.config) as runtime:
            start = await runtime.space_catalog()
            ids = ["device:desk", "device:wall"]
            origin = {"position": [0, 0, 0]}
            invalid = [None, [], {"unselected": origin}]
            invalid += [{ids[0]: v} for v in ({}, dict(origin, angle=2), dict(position=[0, 1]),
                        dict(position=[0, True, 0]), dict(position=[0, 10**500, 0]),
                        dict(origin, scale=[1, 0, 1]), dict(origin, rotation=[0, 0, float("nan")]),
                        dict(origin, scale=[1e308, 1, 1]))]
            for placements in invalid:
                draft = dict(display_ids=ids, placements=placements)
                with self.subTest(placements=placements):
                    with self.assertRaises(ValueError):
                        await runtime.compile_space(draft)
                    with self.assertRaises(ValueError):
                        await runtime.save_space(dict(draft, name="Yard"), revision=start["revision"])
            self.assertEqual(await runtime.space_catalog(), start)

    async def test_competing_space_saves_require_a_fresh_revision(self):
        self.config.devices.append({"driver": "virtual", "device_id": "wall", "pixel_count": 3})
        async with engine.EngineRuntime(self.config) as runtime:
            revision = (await runtime.space_catalog())["revision"]
            values = dict(name="Front yard", display_ids=["device:desk", "device:wall"])
            results = await asyncio.gather(*(runtime.save_space(values, revision=revision) for _ in range(2)),
                                           return_exceptions=True)
            self.assertEqual(sum(isinstance(r, engine.LayoutConflictError) for r in results), 1)
            self.assertEqual(len((await runtime.space_catalog())["spaces"]), 1)

    async def wait_playback(self, runtime, state):
        async with asyncio.timeout(3):
            while (result := await runtime.space_playback())["state"] != state:
                await asyncio.sleep(0.01)
        return result

    async def test_device_display_and_saved_display_share_a_plan_and_one_session(self):
        self.config.devices.append({"driver": "virtual", "device_id": "other", "pixel_count": 3})
        async with engine.EngineRuntime(self.config) as runtime:
            display = await runtime.assemble_display(name="Tree", member_ids=["desk", "other"])
            catalog = await runtime.display_catalog()
            source, = catalog["displays"]
            saved = await runtime.save_display({k: source[k] for k in ("name", "kind", "points", "outputs")},
                                               revision=catalog["revision"])
            revision = saved["revision"]
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.start_display(source["id"], revision=catalog["revision"])
            with self.assertRaises(KeyError):
                await runtime.compile_display("missing")
            for item in saved["items"]:
                key = item["id"]
                plan = await runtime.compile_display(key, revision=revision)
                self.assertIsInstance(plan, engine.PlaybackPlan)
                self.assertEqual(plan.revision, revision)
                draft = await runtime.compile_space({"display_ids": [key]})
                self.assertEqual((plan.routes, plan.points), (draft.routes, draft.points))
                for effect in saved["playback_effects"] + saved["music_effects"]:
                    self.assertEqual(plan.preview(effect), draft.preview(effect))
                live = await runtime.start_display(key, revision=revision, effect="3D: Spin")
                await self.wait_playback(runtime, "playing")
                self.assertEqual((await runtime.playback_status())["display_ids"], [key])
                with self.assertRaises(engine.LayoutConflictError):
                    await runtime.start_space({"display_ids": [key]}, revision=draft.revision)
                await runtime.stop_playback(live["session_id"])
            self.assertEqual(read_inventory(self.config.data_dir).spaces, [])
            await display.remove()
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.compile_display(saved["display_id"], revision=revision)

    async def test_complete_stream_library_palettes_and_pinned_designer_effects(self):
        async with engine.EngineRuntime(self.config) as runtime:
            saved = await runtime.save_preset({"name": "Amber", "layers": [{"generator": "wave"}]})
            catalog = await runtime.space_catalog()
            self.assertEqual(set(catalog["preview_effects"]), set(STREAM_EFFECTS) | {catalog["wave_effect"]})
            self.assertEqual(set(catalog["palettes"]), set((await runtime.list_devices())[0]["palettes"]))
            preset, = catalog["stream_presets"]
            plan = await runtime.compile_display("device:desk")
            style = {"palette": "Candy Cane", "speed": 80}
            for effect in ("3D: Double Helix", "3D: Gyroid", "Stream: Rainbow"):
                rendered = plan.renderer(effect, style=style)
                reference = STREAM_EFFECTS[effect](list(plan.points), lambda: 80,
                    lambda: [tuple(c) for c in catalog["palettes"]["Candy Cane"]])
                for tick in (0, .05, .1):
                    self.assertEqual(rendered(tick), reference(tick))
            clip = plan.preview(preset["id"], style=style)
            self.assertEqual(len(clip), 4 * catalog["preview_fps"] * 12 * 3)
            await runtime.delete_preset(saved["preset"]["id"])
            self.assertEqual(plan.preview(preset["id"], style=style), clip)
            with self.assertRaises(ValueError):
                await runtime.start_display("device:desk", revision=plan.revision, effect=preset["id"])
            self.assertEqual(await runtime.playback_status(), {"state": "idle"})

    async def test_live_edits_preserve_session_and_previous_settings_on_error(self):
        async with engine.EngineRuntime(self.config) as runtime:
            plan = await runtime.compile_display("device:desk")
            await runtime.devices["desk"].command({"brightness": 100})
            style = {"custom_colors": ["#110055"], "speed": 0}
            live = await runtime.start_display("device:desk", revision=plan.revision, effect="3D: Spin", style=style)
            style["custom_colors"].clear()
            key = live["session_id"]
            active = await self.wait_playback(runtime, "playing")
            self.assertEqual(await runtime.devices["desk"].virtual_frame(), ((17, 0, 85),) * 12)
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.update_animation("expired", effect="3D: Snow")
            with self.assertRaises(ValueError):
                await runtime.update_animation(key, effect="3D: Spin", style={"speed": True})
            self.assertEqual((await runtime.playback_status())["style"], active["style"])
            for effect in ("3D: Spin", "Stream: Rainbow", "Wave · 1 m/s"):
                updated = await runtime.update_animation(key, effect=effect, style={"custom_colors": [[29, 41, 53]]})
                self.assertEqual(updated["session_id"], key)
                self.assertEqual(updated["state"], "playing")
                self.assertGreaterEqual(updated["frames"]["desk"], active["frames"]["desk"])
                async with asyncio.timeout(2):
                    while (await runtime.playback_status())["frames"]["desk"] <= updated["frames"]["desk"] + 1:
                        await asyncio.sleep(.01)
                self.assertEqual(await runtime.devices["desk"].virtual_frame(), ((29, 41, 53),) * 12)
            await runtime.stop_playback(key)
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.update_animation(key, effect="3D: Snow")

    async def test_one_display_accepts_music_without_a_space_catalog(self):
        async with engine.EngineRuntime(self.config) as runtime:
            catalog = await runtime.display_catalog()
            key = catalog["items"][0]["id"]
            (self.config.data_dir / "spaces.json").write_text("broken")
            async with runtime.audio_input() as audio:
                live = await runtime.start_display(key, revision=catalog["revision"],
                                                   effect="Bass Pulse", audio_source="sendspin")
                self.assertEqual(live["state"], "waiting")
                await audio.push(AudioState(playing=True, bass=1))
                playing = await self.wait_playback(runtime, "playing")
                self.assertEqual(playing["origin_id"], key)
                await runtime.stop_playback(live["session_id"])

    async def test_display_commands_use_complete_combined_coverage_once_per_device(self):
        async with engine.EngineRuntime(self.config) as runtime:
            catalog = await runtime.display_catalog()
            device, = catalog["devices"]
            keys = []
            for i, part in enumerate((slice(0, 6), slice(6, 12))):
                catalog = await runtime.save_display(dict(name=f"Half {i}", kind="cloud",
                    outputs=device["outputs"][part], points=device["points"][part]), revision=catalog["revision"])
                keys.append(catalog["display_id"])
            with self.assertRaisesRegex(ValueError, "every output"):
                await runtime.command_display(keys[0], {"rgb": [12, 14, 16]}, revision=catalog["revision"])
            self.assertFalse(any(any(c) for c in await runtime.devices["desk"].virtual_frame()))
            rev = (await runtime.space_catalog())["revision"]
            saved = await runtime.save_space(dict(name="Both", display_ids=keys), revision=rev)
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.command_space(saved["space_id"], {"on": True}, revision=rev)
            result = await runtime.command_space(saved["space_id"], {"brightness": 100}, revision=saved["revision"])
            self.assertEqual(result, {"succeeded": ["desk"], "failed": [], "skipped": []})
            await runtime.command_space(saved["space_id"], {"rgb": [20, 40, 80]}, revision=saved["revision"])
            self.assertEqual(await runtime.devices["desk"].virtual_frame(), ((20, 40, 80),) * 12)

    async def test_display_commands_apply_to_both_strands_and_preserve_live_brightness(self):
        self.config.devices.append({"driver": "virtual", "device_id": "wall", "pixel_count": 1})
        async with engine.EngineRuntime(self.config) as runtime:
            await runtime.assemble_display(name="Tree", member_ids=["desk", "wall"])
            catalog = await runtime.display_catalog()
            display = catalog["displays"][0]["id"]
            revision = catalog["revision"]
            await runtime.command_display(display, {"rgb": [18, 52, 86]}, revision=revision)
            live = await runtime.start_display(display, revision=revision)
            await self.wait_playback(runtime, "playing")
            await runtime.command_display(display, {"brightness": 43}, revision=revision)
            self.assertEqual((await runtime.playback_status())["state"], "playing")
            await runtime.stop_playback(live["session_id"])
            for row in await runtime.list_devices():
                self.assertEqual((row["brightness"], row["rgb"]), (43, [18, 52, 86]))
            await runtime.command_display(display, {"on": False}, revision=revision)
            self.assertFalse(any(d["on"] for d in await runtime.list_devices()))

    async def test_single_display_plays_only_after_explicit_partial_output_consent(self):
        async with engine.EngineRuntime(self.config) as runtime:
            displays = await runtime.display_catalog()
            lamp = await runtime.save_display(dict(name="Lamp", kind="point", points=[[0, 0, 0]],
                                                   outputs=displays["devices"][0]["outputs"][4:5]),
                                              revision=displays["revision"])
            draft = dict(display_ids=[lamp["display_id"]])
            plan = await runtime.compile_space(draft)
            self.assertEqual(plan.layout()["outputs"], [dict(device_id="desk", selected=1, total=12)])
            desk = runtime.devices["desk"]
            await desk.command({"rgb": [10, 20, 30], "brightness": 100})
            for args in ({}, {"blackout_unselected": "yes"}, {"speed_mps": True},
                         {"effect": "3D: Spin", "speed_mps": 1}, {"speed_mps": float("nan")},
                         {"speed_mps": -1}, {"effect": "Unknown"}):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    await runtime.start_space(draft, revision=plan.revision, **args)
            self.assertEqual(await runtime.space_playback(), {"state": "idle"})
            before = await desk.virtual_frame()
            self.assertEqual(before, ((10, 20, 30),) * 12)
            started = await runtime.start_space(draft, revision=plan.revision, blackout_unselected=True)
            await self.wait_playback(runtime, "playing")
            self.assertEqual([i for i, rgb in enumerate(await desk.virtual_frame()) if any(rgb)], [4])
            other = await runtime.save_display(dict(name="Other", kind="point", points=[[0, 0, 0]],
                                                    outputs=displays["devices"][0]["outputs"][7:8]),
                                               revision=lamp["revision"])
            # Both selections would black out the other one's slot.
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.start_display(other["display_id"], revision=other["revision"], blackout_unselected=True)
            stopped = await runtime.stop_space(started["session_id"])
            self.assertEqual(stopped["state"], "stopped")
            self.assertEqual(await desk.virtual_frame(), before)
            self.assertEqual(read_inventory(self.config.data_dir).spaces, [])

    async def test_saved_space_rejects_stale_controls_and_yields_to_manual_changes(self):
        self.config.devices.append({"driver": "virtual", "device_id": "wall", "pixel_count": 1})
        async with engine.EngineRuntime(self.config) as runtime:
            revision = (await runtime.space_catalog())["revision"]
            ids = ["device:desk", "device:wall"]
            saved = await runtime.save_space(dict(name="Front", display_ids=ids), revision=revision)
            key = saved["space_id"]
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.start_space(key, revision=revision)
            desk, wall = runtime.devices["desk"], runtime.devices["wall"]
            await wall.command({"on": False})
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.start_space(key, revision=saved["revision"])
            self.assertFalse(any(any(c) for c in await desk.virtual_frame()))
            await wall.command({"on": True})
            first = await runtime.start_space(key, revision=saved["revision"], effect="3D: Rings")
            await self.wait_playback(runtime, "playing")
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.start_space(key, revision=saved["revision"])
            await runtime.stop_space(first["session_id"])
            session = await runtime.start_space(key, revision=saved["revision"], speed_mps=2)
            with self.assertRaises(engine.LayoutConflictError):
                await runtime.stop_space(first["session_id"])
            active = await self.wait_playback(runtime, "playing")
            self.assertEqual(active["session_id"], session["session_id"])
            self.assertEqual(active["speed_mps"], 2)
            await wall.command({"rgb": [14, 80, 11], "brightness": 100})
            await self.wait_playback(runtime, "stopped")
            self.assertEqual(await wall.virtual_frame(), ((14, 80, 11),))
            self.assertEqual(await desk.virtual_frame(), ((0, 0, 0),) * 12)

    async def test_music_preview_and_armed_sendspin_session_use_the_installed_renderer(self):
        async with engine.EngineRuntime(self.config) as runtime:
            draft = dict(display_ids=["device:desk"])
            catalog = await runtime.space_catalog()
            plan = await runtime.compile_space(draft)
            for effect in catalog["music_effects"]:
                self.assertEqual(len(plan.preview(effect)), 4 * catalog["preview_fps"] * 3 * 12)
                armed = await runtime.start_space(draft, revision=plan.revision, effect=effect,
                                                  audio_source="sendspin")
                self.assertEqual(armed["state"], "waiting")
                async with runtime.audio_input() as audio:
                    await audio.push(AudioState(playing=True, bass=0.9, album_colors=[(15, 60, 140)]))
                    await self.wait_playback(runtime, "playing")
                    self.assertTrue(any(any(rgb) for rgb in await runtime.devices["desk"].virtual_frame()))
                self.assertEqual((await runtime.space_playback())["state"], "waiting")
                await runtime.stop_space(armed["session_id"])

    async def test_playback_shutdown_drains_writers_and_releases_all_leases(self):
        async with engine.EngineRuntime(self.config) as runtime:
            draft = dict(display_ids=["device:desk"])
            revision = (await runtime.space_catalog())["revision"]
            started = await runtime.start_space(draft, revision=revision)
            await self.wait_playback(runtime, "playing")
            desk = runtime.manager.devices["desk"]
            self.assertTrue(desk.has_lease(started["session_id"]))
            release = self.enterContext(patch.object(desk, "release_realtime_source",
                                                     wraps=desk.release_realtime_source))
        release.assert_any_call(started["session_id"])

    async def test_display_template_keeps_interleaved_positions_and_slots_together(self):
        self.config.devices.append({"driver": "virtual", "device_id": "star", "pixel_count": 2})
        async with engine.EngineRuntime(self.config) as runtime:
            display = await runtime.assemble_display(name="Tree", member_ids=["desk", "star"], arrangement="interleaved")
            catalog = await runtime.display_catalog()
            source, = catalog["displays"]
            desk, star = catalog["devices"]
            self.assertEqual(source["outputs"][:4], [desk["outputs"][0], star["outputs"][0],
                                                    desk["outputs"][1], star["outputs"][1]])
            live = await runtime.compile_displays([source["id"]])
            self.assertEqual(live.points, tuple(map(tuple, source["points"])))
            choices = (await runtime.space_catalog())["displays"]
            self.assertEqual(choices[-1]["conflicts"], ["device:desk", "device:star"])
            with self.assertRaisesRegex(ValueError, "Output assigned"):
                await runtime.compile_space({"display_ids": [source["id"], desk["id"]]})
            saved = await runtime.save_display({k: source[k] for k in ("name", "kind", "points", "outputs")},
                                               revision=catalog["revision"])
            with self.assertRaisesRegex(ValueError, "Output assigned"):
                await runtime.compile_displays([source["id"], saved["display_id"]])
            await display.remove()
            with self.assertRaises(KeyError):
                await runtime.compile_displays([source["id"]])
            source["points"][0][0] = 99
            plan = await runtime.compile_displays([saved["display_id"]])
            self.assertEqual(plan.points[0][0], 1)
            buffers = {"desk": [None] * 12, "star": [None] * 2}
            plan.scatter([(i, 0, 0) for i in range(14)], buffers)
            self.assertEqual(buffers["star"], [(1, 0, 0), (3, 0, 0)])

    async def test_engine_positions_follow_outputs_across_reverse_restart_and_replacement(self):
        registry = engine.DriverRegistry()
        ids = ["a", "b"]
        defaults = [(0, 0, 0.5)] * 2
        registry.register("fixture", lambda cfg: VirtualDriver(
            2, display_layout=engine.DisplayLayout("area", defaults, ids, ids)))
        self.config.devices.append({"driver": "fixture", "device_id": "room"})
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            target = runtime.devices["room"]
            revision = (await target.map_info())["placement"]["revision"]
            for invalid in ([], [[0, 0, 1]], [[0, 0, 1], [1.1, 0, 1]], [None, None],
                            [[0, True, 0], [0, 1, 0]], [[0, 0, float("nan")]] * 2):
                with self.subTest(points=invalid), self.assertRaises(ValueError):
                    await target.set_layout(invalid, revision=revision)
            with self.assertRaises(ValueError):
                await runtime.devices["desk"].set_layout(defaults, revision=revision)
            positions = [[-1, 0, 1], [1, 0, 0]]
            saved = await target.set_layout(positions, revision=revision)
            positions[0][0] = 0
            self.assertEqual(saved["source"], "engine")
            self.assertEqual(saved["leds"][0]["x"], -1)
            with self.assertRaises(engine.LayoutConflictError):
                await target.set_layout(None, revision=revision)
            await target.reset_calibration(clear_saved=True)
            await target.update_config({"reverse": True})
            rev = await target.map_info()
            self.assertEqual(rev["source"], "engine")
            self.assertEqual(rev["leds"][0]["x"], 1)
            self.assertEqual(rev["placement"]["labels"], ["b", "a"])
            with self.assertRaises(engine.LayoutConflictError):
                await target.set_layout(None, revision=saved["placement"]["revision"])
            await target.set_layout([[0.8, 0, 0], [-1, 0, 1]], revision=rev["placement"]["revision"])
            await target.update_config({"reverse": False})
        self.config.devices.clear()
        ids.reverse()
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            target = runtime.devices["room"]
            info = await target.map_info()
            self.assertEqual([p["x"] for p in info["leds"]], [0.8, -1])
            self.assertFalse(info["placement"]["stale"])
            with self.assertRaises(engine.LayoutConflictError):
                await target.set_layout(None, revision=rev["placement"]["revision"])
        ids[0] = "replacement"
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            target = runtime.devices["room"]
            info = await target.map_info()
            self.assertEqual(info["source"], "driver")
            self.assertTrue(info["placement"]["stale"])
            rev = info["placement"]["revision"]
            with self.assertRaises(engine.LayoutConflictError):
                await target.set_layout(defaults, revision=rev)
            restored = await target.set_layout(None, revision=rev)
            self.assertFalse(restored["placement"]["stale"])
            self.assertFalse((self.config.data_dir / "layout_room.json").exists())

    async def test_identification_yields_to_commands_and_refuses_active_playback(self):
        registry = engine.DriverRegistry()
        output = VirtualDriver(2, display_layout=engine.DisplayLayout("area", [(0, 0, 0.5)] * 2, ["a", "b"]))
        registry.register("fixture", lambda cfg: output)
        self.config.devices.append({"driver": "fixture", "device_id": "room"})
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            target = runtime.devices["room"]
            revision = (await target.map_info())["placement"]["revision"]
            identify = asyncio.create_task(target.identify_output(1, revision=revision))
            async with asyncio.timeout(3):
                while (await target.snapshot())["effect"] != "Identify":
                    await asyncio.sleep(0.01)
            with self.assertRaises(engine.LayoutConflictError):
                await target.identify_output(0, revision=revision)
            await target.command({"rgb": [50, 100, 150], "brightness": 100})
            await identify
            self.assertEqual(output.last_frame, ((50, 100, 150),) * 2)
            await target.command({"effect": next(iter(STREAM_EFFECTS))})
            with self.assertRaises(engine.LayoutConflictError):
                await target.identify_output(0, revision=revision)
            await target.command({"stop_effect": True})
            await target.command({"on": False})
            identify = asyncio.create_task(target.identify_output(0, revision=revision))
            async with asyncio.timeout(3):
                while (await target.snapshot())["effect"] != "Identify":
                    await asyncio.sleep(0.01)
            identify.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await identify
            self.assertFalse((await target.snapshot())["on"])
            await target.remove()
            with self.assertRaises(KeyError):
                await target.identify_output(0, revision=revision)

    async def test_running_device_and_display_pin_placement_until_next_start(self):
        registry = engine.DriverRegistry()
        output = VirtualDriver(1, display_layout=engine.DisplayLayout("point", [(0, 0, 0.5)], ["bulb"]))
        registry.register("lamp", lambda cfg: output)
        self.config.devices.append({"driver": "lamp", "device_id": "lamp"})
        renderers = []

        def build(points, *_):
            renderers.append(points)
            return lambda t: [(round(z * 200), 0, 0) for _, _, z in points]

        async def wait_for_red(value):
            async with asyncio.timeout(3):
                while output.last_frame[0][0] != value:
                    await asyncio.sleep(0.01)

        with patch.dict(STREAM_EFFECTS, {"3D: Placement test": build}):
            async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
                lamp = runtime.devices["lamp"]
                room = await runtime.assemble_display(name="Room", member_ids=["lamp", "desk"])
                for i, (target, start, end, height) in enumerate(((lamp, 100, 180, 0.9), (room, 90, 20, 0.2))):
                    await target.command({"effect": "3D: Placement test"})
                    await wait_for_red(start)
                    rev = (await lamp.map_info())["placement"]["revision"]
                    await lamp.set_layout([[0, 0, height]], revision=rev)
                    self.assertEqual(renderers[-1][0][2], start / 200)
                    await target.command({"stop_effect": True})
                    await target.command({"effect": "3D: Placement test"})
                    await wait_for_red(end)
                    self.assertEqual(len(renderers), (i + 1) * 2)
                    await target.command({"stop_effect": True})

    async def test_builtin_3d_effect_uses_new_placement_on_restart(self):
        registry = engine.DriverRegistry()
        output = VirtualDriver(2, display_layout=engine.DisplayLayout(
            "area", ((0.0, 0.0, 0.1), (0.0, 0.0, 0.9)), ("a", "b"),
        ))
        registry.register("room", lambda cfg: output)
        self.config.devices.append({"driver": "room", "device_id": "room"})
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            target = runtime.devices["room"]
            await target.command({"effect": "3D: Gyroid", "brightness": 100})
            async with asyncio.timeout(3):
                while not output.last_frame or output.last_frame[0] == output.last_frame[1]:
                    await asyncio.sleep(0.01)
            stream_thread = runtime.manager.devices["room"]._stream_thread
            rev = (await target.map_info())["placement"]["revision"]
            await target.set_layout([[0.0, 0.0, 0.9], [0.0, 0.0, 0.9]], revision=rev)
            self.assertIs(runtime.manager.devices["room"]._stream_thread, stream_thread)
            await target.command({"stop_effect": True})
            await target.command({"effect": "3D: Gyroid"})
            async with asyncio.timeout(3):
                while output.last_frame[0] != output.last_frame[1] or output.last_frame[0] == (0, 0, 0):
                    await asyncio.sleep(0.01)
            self.assertIsNot(runtime.manager.devices["room"]._stream_thread, stream_thread)
            await target.command({"stop_effect": True})

    async def test_reversed_display_layout_without_placement_stays_aligned(self):
        registry = engine.DriverRegistry()
        pts = ((-1.0, 0.0, 0.0), (1.0, 0.0, 1.0))

        def make_cal(cfg):
            driver = VirtualDriver(2, reverse=cfg.reverse)
            driver._capabilities = engine.DeviceCapabilities(
                2,
                calibration_layout=engine.CalibrationLayout.one_to_one(2),
                display_layout=engine.DisplayLayout("strip", pts, ("a", "b"), ("Left", "Right")),
            )
            return driver

        def make_ro(cfg):
            return VirtualDriver(
                2, reverse=cfg.reverse,
                display_layout=engine.DisplayLayout("area", pts, (), ("Left", "Right")),
            )

        registry.register("cal_strip", make_cal)
        registry.register("ro_area", make_ro)
        self.config.devices = [
            {"driver": "cal_strip", "device_id": "cal", "reverse": True},
            {"driver": "ro_area", "device_id": "ro", "reverse": False},
        ]
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            cal, ro = runtime.devices["cal"], runtime.devices["ro"]
            cal_info = await cal.map_info()
            self.assertNotIn("placement", cal_info)
            self.assertEqual([p["x"] for p in cal_info["leds"]], [1.0, -1.0])
            ro_info = await ro.map_info()
            self.assertNotIn("placement", ro_info)
            self.assertEqual([p["x"] for p in ro_info["leds"]], [-1.0, 1.0])

            catalog_before = await runtime.display_catalog()
            cal_src = next(d for d in catalog_before["devices"] if d["device_id"] == "cal")
            self.assertEqual(cal_src["labels"], ["Right", "Left"])
            self.assertEqual(cal_src["points"], [[1.0, 0.0, 1.0], [-1.0, 0.0, 0.0]])

            await cal.update_config({"reverse": False})
            await ro.update_config({"reverse": True})
            self.assertEqual([p["x"] for p in (await cal.map_info())["leds"]], [-1.0, 1.0])
            self.assertEqual([p["x"] for p in (await ro.map_info())["leds"]], [1.0, -1.0])
            catalog_after = await runtime.display_catalog()
            cal_unrev = next(d for d in catalog_after["devices"] if d["device_id"] == "cal")
            ro_rev = next(d for d in catalog_after["devices"] if d["device_id"] == "ro")
            self.assertEqual(cal_unrev["labels"], ["Left", "Right"])
            self.assertEqual(cal_unrev["points"], [[-1.0, 0.0, 0.0], [1.0, 0.0, 1.0]])
            self.assertEqual(cal_unrev["outputs"], list(reversed(cal_src["outputs"])))
            self.assertEqual(ro_rev["labels"], ["Right", "Left"])
            self.assertEqual(ro_rev["points"], [[1.0, 0.0, 1.0], [-1.0, 0.0, 0.0]])

    async def test_display_rejects_extreme_coordinates_and_ignores_retired_json(self):
        registry = engine.DriverRegistry()
        registry.register("lamp", lambda cfg: VirtualDriver(
            1, display_layout=engine.DisplayLayout("point", ((0.0, 0.0, 0.5),), ("bulb",)),
        ))
        self.config.devices.append({"driver": "lamp", "device_id": "lamp"})
        layout_path = self.config.data_dir / "layout_lamp.json"
        layout_path.write_text(json.dumps({
            "version": True, "device_id": "lamp", "driver": "lamp", "kind": "point",
            "positions": {"bulb": [0.5, 0.0, 0.5]},
        }))
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            lamp = runtime.devices["lamp"]
            info = await lamp.map_info()
            self.assertEqual(info["source"], "driver")
            self.assertTrue(info["placement"]["stale"])
            catalog = await runtime.display_catalog()
            key = catalog["devices"][0]["outputs"][0]
            for bad_point in ([1e308, 0, 0], [0, -10001, 0], [0, 0, 10**400]):
                with self.subTest(point=bad_point), self.assertRaises(ValueError):
                    await runtime.save_display(
                        {"name": "Far", "kind": "point", "outputs": [key], "points": [bad_point]},
                        revision=catalog["revision"],
                    )
            displays_path = self.config.data_dir / "displays.json"
            displays_path.write_text(json.dumps({"version": True, "displays": []}))
            # An obsolete import file can no longer affect the live catalog.
            self.assertEqual(await runtime.display_catalog(), catalog)
        with self.assertRaises(engine.EngineNotRunningError):
            await lamp.set_layout(None, revision="")
        with self.assertRaises(engine.EngineNotRunningError):
            await runtime.compile_displays([])

    async def test_joint_camera_map_display_copy_survives_rescan_and_display_deletion(self):
        registry = engine.DriverRegistry()

        def make_cal(cfg):
            driver = VirtualDriver(2)
            driver._capabilities = engine.DeviceCapabilities(
                2,
                calibration_layout=engine.CalibrationLayout.one_to_one(2),
                display_layout=engine.DisplayLayout(
                    "strip", ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0)), (f"{cfg.device_id}-0", f"{cfg.device_id}-1"),
                ),
            )
            return driver

        registry.register("cal_strip", make_cal)
        self.config.devices = [
            {"driver": "cal_strip", "device_id": "left"},
            {"driver": "cal_strip", "device_id": "right"},
        ]
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            display = await runtime.assemble_display(name="Joint", member_ids=["left", "right"])
            await display.add_calibration_capture(0, [
                {"index": 0, "u": 0.2, "v": 0.8}, {"index": 1, "u": 0.4, "v": 0.6},
                {"index": 2, "u": 0.6, "v": 0.4}, {"index": 3, "u": 0.8, "v": 0.2},
            ])
            await display.solve_calibration()
            self.assertTrue((await display.snapshot())["has_joint_camera_map"])
            catalog = await runtime.display_catalog()
            source, = catalog["displays"]
            self.assertTrue(source["has_joint_camera_map"])
            self.assertEqual(source["assembly"]["arrangement"], "joint_camera_map")
            invalid = {**source["assembly"], "device_ids": ["right", "left"]}
            with self.assertRaisesRegex(ValueError, "joint map"):
                await runtime.save_display(dict(name="Tree", assembly=invalid), display_id=source["id"],
                                           revision=catalog["revision"])
            catalog = await runtime.save_display(dict(name="Tree", assembly={"device_ids": ["left", "right"]}),
                                                 display_id=source["id"], revision=catalog["revision"])
            self.assertEqual(catalog["displays"][0]["points"], source["points"])
            self.assertEqual(catalog["displays"][0]["id"], source["id"])
            saved = await runtime.save_display(
                {k: source[k] for k in ("name", "kind", "points", "outputs")},
                revision=catalog["revision"],
            )
            copy_target = runtime.display_target(saved["display_id"])
            self.assertEqual((await copy_target.snapshot())["razer_count"], 0)
            with self.assertRaisesRegex(ValueError, "layout editor"):
                await copy_target.reset_calibration(clear_saved=True)
            expected_points = tuple(tuple(p) for p in source["points"])
            # Rescan the display with different positions, then delete the assembly.
            await display.reset_calibration(clear_saved=False)
            await display.add_calibration_capture(0, [
                {"index": 0, "u": 0.9, "v": 0.1}, {"index": 1, "u": 0.7, "v": 0.3},
                {"index": 2, "u": 0.3, "v": 0.7}, {"index": 3, "u": 0.1, "v": 0.9},
            ])
            await display.solve_calibration()
            rescanned, copy = (await runtime.display_catalog())["displays"]
            self.assertEqual(copy["points"], source["points"])
            self.assertNotEqual(tuple(tuple(p) for p in rescanned["points"]), expected_points)
            await display.remove()
            plan = await runtime.compile_displays([saved["display_id"]])
            self.assertEqual(plan.points, expected_points)

    async def test_display_geometry_survives_edits_restart_and_display_composition(self):
        registry = engine.DriverRegistry()
        layouts = {
            "lamp": engine.DisplayLayout("point", ((0, 0, 0.5),)),
            "shelf": engine.DisplayLayout("strip", ((-1, 0, 0), (1, 0, 0))),
            "room": engine.DisplayLayout("area", ((-1, 1, 0), (0, 0, 0.5), (1, -1, 1))),
        }

        def create(config):
            layout = layouts[config.device_id]
            return VirtualDriver(len(layout.points), display_layout=layout)

        registry.register("display", create)
        self.config.devices.extend({"driver": "display", "device_id": key} for key in layouts)
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            self.assertEqual((await runtime.devices["desk"].map_info())["source"], "cone")
            for key, layout in layouts.items():
                target = runtime.devices[key]
                self.assertEqual((await target.snapshot())["display_type"], layout.kind)
                await target.update_config({"turns": 6, "top_down": True})
                await target.reset_calibration(clear_saved=True)
                info = await target.map_info()
                self.assertEqual(info["source"], "driver")
                self.assertEqual(tuple((p["x"], p["y"], p["z"]) for p in info["leds"]), layout.points)
            display = await runtime.assemble_display(name="Mixed", member_ids=["lamp", "shelf", "room", "desk"])
            info = await display.map_info()
            self.assertEqual(info["member_display_types"], ["point", "strip", "area", "strand"])
            self.assertEqual(info["led_count"], 18)
            self.assertEqual(info["leds"][0]["z"], 0.125)
            self.assertEqual(info["leds"][5]["z"], 0.75)
        self.config.devices.clear()
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            self.assertEqual((await runtime.devices["room"].map_info())["leds"][2]["y"], -1.0)

    async def test_registration_fields_are_immutable_and_checked_before_callbacks(self):
        registry = engine.DriverRegistry()
        fields = [
            engine.DriverOption("port", "  Panel port ", "integer", minimum=1, maximum=4),
            engine.DriverOption("address", "Address"),
            engine.DriverOption("flip", "Flip", "boolean", required=False),
        ]
        create = Mock(return_value=VirtualDriver(4))
        validate = Mock()
        registry.register("panel", create, label=" RGB panel  ", options=fields, validate=validate)
        fields.clear()
        runtime = engine.EngineRuntime(self.config, drivers=registry)
        registry.register("late", Mock())
        with self.assertRaises(engine.EngineNotRunningError):
            _ = runtime.drivers
        async with runtime:
            self.assertEqual([d.name for d in runtime.drivers], [*sorted(registry.enabled_builtins), "panel"])
            info = runtime.drivers[-1]
            self.assertIsInstance(info, engine.DriverInfo)
            self.assertEqual((info.label, info.discoverable), ("RGB panel", False))
            self.assertEqual(info.options[0].label, "Panel port")
            self.assertEqual([f.name for f in info.options], ["port", "address", "flip"])
            with self.assertRaises(AttributeError):
                info.options[0].minimum = 0
            base = {"driver": "panel", "device_id": "wall"}
            valid = {"port": 4, "address": "left"}
            for change in ({"port": 0}, {"port": 5}, {"port": True}, {"port": 1.0},
                           {"port": float("nan")}, {"port": float("inf")}, {"flip": 1}, {"flip": None},
                           {"address": " "}, {"other": 3}, {"port": "1"}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    await runtime.add_device({**base, "options": {**valid, **change}})
            with self.assertRaisesRegex(ValueError, "Missing driver option"):
                await runtime.add_device(base)
            create.assert_not_called()
            validate.assert_not_called()
            await runtime.add_device({**base, "options": valid})
            validate.assert_called_once()
            self.assertEqual(create.call_args.args[0].options, valid)

    async def test_typed_options_preflight_the_entire_saved_inventory(self):
        registry = engine.DriverRegistry()
        create = Mock()
        registry.register("panel", create, options=[engine.DriverOption("width", "Width", "integer")])
        inventory = self.config.data_dir / "devices.json"
        original = json.dumps([
            {"driver": "panel", "device_id": "first", "options": {"width": 4}},
            {"driver": "panel", "device_id": "second", "options": {"width": True}},
        ])
        inventory.write_text(original)
        with self.assertRaisesRegex(ValueError, "Invalid integer option: width"):
            await engine.EngineRuntime(self.config, drivers=registry).start()
        create.assert_not_called()
        self.assertEqual(inventory.read_text(), original)

    async def test_discovery_validates_typed_options_before_opening_devices(self):
        registry = engine.DriverRegistry()
        create = Mock(return_value=VirtualDriver(4))
        registry.register("panel", create, options=[
            engine.DriverOption("flip", "Flip", "boolean", required=False),
        ], discover=lambda timeout: [
            {"device_id": "bad", "options": {"flip": None}},
            {"device_id": "good", "options": {"flip": False}},
        ])
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            with self.assertLogs(level="WARNING") as logs:
                rows = await runtime.discover(driver="panel")
            self.assertIn("Invalid boolean option: flip", logs.output[0])
            self.assertEqual([row["id"] for row in rows], ["desk", "good"])
            create.assert_called_once()
            self.assertEqual(create.call_args.args[0].options, {"flip": False})

    async def test_runtime_selection_only_narrows_builtins_and_preserves_empty_schema(self):
        registry = engine.DriverRegistry(builtins=("virtual",))
        registry.register("panel", lambda cfg: VirtualDriver(4), options=[])
        config = engine.RuntimeConfig(data_dir=self.config.data_dir, builtin_drivers=[], auto_discover=False)
        runtime = engine.EngineRuntime(config, drivers=registry)
        config.builtin_drivers.append("virtual")
        async with runtime:
            panel, = runtime.drivers
            self.assertEqual((panel.name, panel.options), ("panel", ()))
            with self.assertRaisesRegex(ValueError, "Unknown device driver"):
                await runtime.add_device(self.config.devices[0])
            entry = {"driver": "panel", "device_id": "wall"}
            with self.assertRaisesRegex(ValueError, "Unknown driver option"):
                await runtime.add_device({**entry, "options": {"width": 4}})
            await runtime.add_device(entry)
        self.assertIn("virtual", registry)
        with self.assertRaisesRegex(ValueError, "disabled by the host"):
            engine.EngineRuntime(config, drivers=engine.DriverRegistry(builtins=()))

    async def test_default_drivers_follow_the_installation(self):
        registry = engine.DriverRegistry()
        lan = {"ip": "192.0.2.1"}
        names = {"h6870", "panel"}
        if SceneCatalog is not None:
            self.assertEqual(registry.enabled_builtins, {"virtual", "h6870"})
            self.assertEqual(engine.validate_device_entry(lan), ("h6870", lan["ip"]))
            self.assertEqual(engine.validate_device_entry(lan, drivers=names), ("h6870", lan["ip"]))
            return

        self.assertEqual(registry.enabled_builtins, {"virtual"})
        with self.assertRaisesRegex(ValueError, "reserved"):
            registry.register("h6870", Mock())
        hint = r"wavefront-engine\[h6870\]"
        for builtins in (("h6870",), ("virtual", "h6870")):
            with self.subTest(builtins=builtins), self.assertRaisesRegex(ValueError, hint):
                engine.DriverRegistry(builtins=builtins)
        with self.assertRaisesRegex(ValueError, hint):
            engine.validate_device_entry(lan)
        with self.assertRaisesRegex(ValueError, hint):
            engine.validate_device_entry(lan, drivers=names)
        with self.assertRaisesRegex(ValueError, hint):
            engine.RuntimeConfig(builtin_drivers=["h6870"])
        with self.assertRaisesRegex(ValueError, hint):
            engine.EngineConfig.from_mapping({"builtin_drivers": ["h6870"]})

        for row in (lan, {"driver": "h6870", **lan}):
            seeded = engine.RuntimeConfig(data_dir=self.config.data_dir, devices=[*self.config.devices, row])
            with (self.subTest(row=row), patch("socket.socket", side_effect=AssertionError("Unexpected LAN access")),
                  self.assertRaisesRegex(ValueError, hint)):
                await engine.EngineRuntime(seeded).start()
            self.assertFalse((seeded.data_dir / "inventory.sqlite3").exists())

        self.config.auto_discover = True
        with patch("socket.socket", side_effect=AssertionError("Unexpected LAN access")):
            async with engine.EngineRuntime(self.config) as runtime:
                self.assertEqual(await runtime.scene_catalog(), {"scenes": [], "favorite_scenes": []})
                with self.assertRaisesRegex(ValueError, hint):
                    await runtime.discover(driver="h6870")
                with self.assertRaisesRegex(ValueError, hint):
                    await runtime.add_lan_address("192.0.2.1")
                with self.assertRaisesRegex(ValueError, hint):
                    await runtime.add_device({"driver": "h6870", "ip": "192.0.2.1"})
                with self.assertRaisesRegex(ValueError, hint):
                    engine.ManagedDevice("tree", "192.0.2.1", "Tree", runtime.manager.catalog,
                                      self.config.data_dir, Mock())
                self.assertEqual(list(runtime.devices), ["desk"])

        create, scan = Mock(), Mock()
        registry.register("panel", create, discover=scan)
        # A JSON installation must be tested in a directory without a database.
        self.config.data_dir = Path(self.enterContext(TemporaryDirectory()))
        inventory = self.config.data_dir / "devices.json"
        original = '[{"driver": "panel", "device_id": "wall"}, {"ip": "192.0.2.1"}]'
        inventory.write_text(original)
        with self.assertRaisesRegex(ValueError, hint):
            await engine.EngineRuntime(self.config, drivers=registry).start()
        self.assertEqual(inventory.read_text(), original)
        create.assert_not_called()
        scan.assert_not_called()

    async def test_runtime_uses_public_managed_device(self):
        async with engine.EngineRuntime(self.config) as runtime:
            self.assertIs(type(runtime.manager.devices["desk"]), engine.ManagedDevice)

    def test_calibration_contract_is_available_to_external_drivers(self):
        layout = engine.CalibrationLayout.one_to_one(12)
        caps = engine.DeviceCapabilities(12, calibration_layout=layout)
        self.assertEqual(layout.addresses, tuple((i,) for i in range(12)))
        self.assertEqual(caps.to_dict()["calibration_pixel_count"], 12)
        self.assertNotIn("calibration_layout", caps.to_dict())

    async def test_registered_layout_drives_patterns_fixed_solver_and_live_beacons(self):
        layout = engine.CalibrationLayout(13, ((12, 0),) + tuple((i,) for i in range(1, 12)))
        output = VirtualDriver(layout.pixel_count)
        output._capabilities = engine.DeviceCapabilities(layout.pixel_count, calibration_layout=layout)
        output.prepare_calibration = Mock()
        output.write_calibration = Mock()
        registry = engine.DriverRegistry(builtins=())
        registry.register("panel", lambda cfg: output)
        config = engine.RuntimeConfig(data_dir=self.config.data_dir, auto_discover=False,
                                      devices=[{"driver": "panel", "device_id": "wall"}])
        async with engine.EngineRuntime(config, drivers=registry) as runtime:
            target = runtime.devices["wall"]
            await target.show_calibration_pattern("single", k=11, arm=True)
            self.assertEqual(output.write_calibration.call_args.args[0], [(0, 0, 0)] * 11 + [(255, 255, 255)])
            await target.show_calibration_pattern("release")
            await target.add_calibration_capture(0, [{"index": 0, "u": 0.25, "v": 0.5}])
            saved = await target.solve_calibration()
            self.assertNotIn("sku", saved)
            self.assertEqual([p["observed_views"] for p in saved["leds"]], [1] + [0] * 11 + [1])
            output.write_calibration.reset_mock()
            async with target.live_calibration() as scan:
                self.assertEqual((scan.info["led_count"], scan.info["codebook"]["count"]), (13, 12))
                async with asyncio.timeout(3):
                    event = await anext(scan.events())
                self.assertEqual(event["type"], "slot")
                self.assertEqual(len(output.write_calibration.call_args.args[0]), 12)

    async def test_runtime_options_are_isolated_from_host_and_driver_settings(self):
        devices = [{"driver": "panel", "device_id": "panel", "options": {"pins": [4]}}]
        host = engine.EngineConfig(data_dir=self.config.data_dir, devices=devices, auto_discover=False,
                                   default_fps=21, max_fps=32, api_port=8822, sendspin_url="ws://host")
        settings = host.runtime_config()
        self.assertIsInstance(settings, engine.RuntimeConfig)
        self.assertEqual(engine.EngineConfig().runtime_config(), engine.RuntimeConfig())
        runtimes = [engine.EngineRuntime(config) for config in (host, settings)]
        devices[0]["options"]["pins"].append(5)
        self.assertEqual(settings.devices[0]["options"]["pins"], [4])
        settings.devices[0]["options"]["pins"].clear()
        for runtime in runtimes:
            self.assertEqual(runtime.manager.options, {
                "devices": [{"driver": "panel", "device_id": "panel", "options": {"pins": [4]}}],
                "data_dir": str(self.config.data_dir), "auto_discover": False, "default_fps": 21, "max_fps": 32,
            })

    def test_runtime_config_rejects_invalid_and_mutated_settings(self):
        with self.assertRaises(TypeError):
            engine.RuntimeConfig(21)
        with self.assertRaisesRegex(TypeError, "same installation"):
            engine.EngineRuntime(object())
        for name, value in (("default_fps", True), ("max_fps", 30.5), ("auto_discover", "false"),
                            ("data_dir", "tmp"), ("devices", ())):
            with self.subTest(name=name):
                with self.assertRaisesRegex(TypeError, name):
                    engine.RuntimeConfig(**{name: value})
                config = engine.RuntimeConfig(data_dir=self.config.data_dir)
                setattr(config, name, value)
                with self.assertRaisesRegex(TypeError, name):
                    engine.EngineRuntime(config)

    async def test_runtime_config_controls_initial_and_maximum_frame_rate(self):
        config = engine.RuntimeConfig(
            data_dir=self.config.data_dir, auto_discover=False, devices=self.config.devices,
            default_fps=21, max_fps=32,
        )
        async with engine.EngineRuntime(config) as runtime:
            desk = runtime.devices["desk"]
            self.assertEqual((await desk.snapshot())["stream_fps"], 21)
            await desk.command({"stream_fps": 49})
            self.assertEqual((await desk.snapshot())["stream_fps"], 32)

    async def test_inventory_subscription_and_restart(self):
        async with engine.EngineRuntime(self.config) as runtime:
            expected_scenes = SceneCatalog().summary_list() if SceneCatalog is not None else []
            self.assertEqual((await runtime.scene_catalog())["scenes"], expected_scenes)
            async with runtime.events() as events, asyncio.timeout(5):
                self.assertEqual((await anext(events))["type"], "snapshot")
                desk = runtime.devices["desk"]
                await desk.command({"rgb": [10, 20, 30], "brightness": 100})
                self.assertEqual(await anext(events), {"type": "live_display_update", "display": engine.live_display(await desk.snapshot())})
                shelf = await runtime.add_device({"driver": "virtual", "device_id": "shelf", "pixel_count": 5})
                self.assertEqual(await anext(events), {"type": "live_display_update", "display": engine.live_display(await shelf.snapshot())})
                display = await runtime.assemble_display(
                    name="Room", member_ids=["desk", "shelf"], arrangement="interleaved",
                )
                self.assertEqual((await anext(events))["type"], "live_displays_update")
            await display.command({"rgb": [20, 40, 60], "brightness": 50})
            for name, size in (("desk", 12), ("shelf", 5)):
                self.assertEqual(await runtime.devices[name].virtual_frame(), ((10, 20, 30),) * size)
            saved = await runtime.save_preset({"name": "Wave demo", "layers": [{"generator": "wave"}]})
        self.assertFalse(runtime.running)
        with self.assertRaises(engine.EngineNotRunningError):
            await desk.snapshot()
        async with engine.EngineRuntime(self.config) as restarted:
            room = restarted.live_displays[display.display_id]
            self.assertEqual((await room.snapshot())["member_ids"], ["desk", "shelf"])
            self.assertEqual(await restarted.list_presets(), [saved["preset"]])
            async with restarted.designer() as preview, asyncio.timeout(5):
                await preview.configure({"target": room, "preset": saved["preset"]})
                frame = await anext(preview.frames())
                self.assertEqual(len(frame.pixels), 17)
                self.assertIsInstance(frame.audio, AudioState)

    async def test_recovery_is_opt_in_and_verifies_once_without_rearming(self):
        class LevelCheck(engine.RecoveryPlan):
            def observe(self, reported, *, command, final):
                reported["rgb"][0] = 77
                return reported.get("brightness") == 20

            def retry(self, driver):
                driver.set_brightness(self.edit.brightness)
                return True

        def plan(edit, previous):
            previous["rgb"][0] = 88
            return LevelCheck(edit, "brightness", edit.sent_at + 5)

        policy = Mock(side_effect=plan)
        registry = engine.DriverRegistry(builtins=())
        drivers = {}
        for name in ("panel", "plain"):
            output = Mock(pixel_count=2, reverse=False, capabilities=engine.DeviceCapabilities(2, status_readback=True))
            output.read_status.return_value = {"on": True, "brightness": 20, "rgb": [1, 2, 3], "kelvin": 0}
            drivers[name] = output
            registry.register(name, lambda cfg: drivers[cfg.driver], recovery=policy if name == "panel" else None)
        config = engine.RuntimeConfig(data_dir=self.config.data_dir, auto_discover=False)
        async with engine.EngineRuntime(config, drivers=registry) as runtime, asyncio.timeout(8):
            for name in drivers:
                device = await runtime.add_device({"driver": name, "device_id": name})
                state = await device.command({"brightness": 50})
                self.assertEqual(state["reported_state"]["rgb"], [1, 2, 3])
            # One initial reply, three misses, then three verification misses only for the opted-in driver.
            while drivers["panel"].read_status.call_count < 7 or drivers["plain"].read_status.call_count < 4:
                await asyncio.sleep(0.01)
            for name in drivers:
                state = await runtime.devices[name].snapshot()
                self.assertEqual(state["reported_state"]["rgb"], [1, 2, 3])
        self.assertEqual(drivers["panel"].set_brightness.call_count, 2)
        self.assertEqual(drivers["panel"].read_status.call_count, 7)
        drivers["plain"].set_brightness.assert_called_once_with(50)
        self.assertEqual(drivers["plain"].read_status.call_count, 4)
        policy.assert_called_once()
        edit = policy.call_args.args[0]
        self.assertIsInstance(edit, engine.RecoveryEdit)
        self.assertEqual(edit.command, {"brightness"})
        self.assertEqual(edit.driver, "panel")

    async def test_discovered_driver_and_control_snapshot(self):
        registry = engine.DriverRegistry()

        def discover(timeout):
            self.assertEqual(timeout, 0.25)
            return [{"device_id": "wall", "options": {"pixels": 7}}]

        registry.register("panel", lambda cfg: VirtualDriver(cfg.options["pixels"]), discover=discover)
        async with engine.EngineRuntime(self.config, drivers=registry) as runtime:
            rows = await runtime.discover(driver="panel", timeout=0.25)
            self.assertEqual([row["id"] for row in rows], ["desk", "wall"])
            controls = await runtime.control_snapshot()
            self.assertIsInstance(controls, engine.ControlSnapshot)
            desk, wall = controls.devices
            self.assertEqual((desk.capabilities.pixel_count, wall.capabilities.pixel_count), (12, 7))
            self.assertEqual(wall.target, runtime.devices["wall"])
            await wall.target.command({"rgb": [4, 20, 30], "brightness": 75})
            self.assertEqual((await runtime.control_snapshot()).devices[1].brightness, 75)

    async def test_application_only_discovery_and_restart_without_lan(self):
        registry = engine.DriverRegistry(builtins=())
        entry = {"device_id": "wall", "options": {"pixels": 7}}
        scan = Mock(return_value=[entry])
        created = []

        def create(cfg):
            output = VirtualDriver(cfg.options["pixels"])
            created.append(output)
            return output

        registry.register("panel", create, discover=scan)
        config = engine.RuntimeConfig(data_dir=self.config.data_dir)
        with (
            patch("socket.socket", side_effect=AssertionError("Unexpected LAN access")),
            patch.object(SceneCatalog, "_load", side_effect=AssertionError("Unexpected H6870 catalog"))
            if SceneCatalog is not None else nullcontext(),
        ):
            async with engine.EngineRuntime(config, drivers=registry) as runtime:
                scan.assert_called_once()
                self.assertEqual(list(runtime.devices), ["wall"])
                self.assertEqual(await runtime.scene_catalog(), {"scenes": [], "favorite_scenes": []})
                self.assertEqual((await runtime.control_snapshot()).favorite_scenes, ())
                with self.assertRaisesRegex(ValueError, "Unknown scene"):
                    await runtime.devices["wall"].command({"scene": "Classic Christmas"})
                await runtime.discover()
                self.assertEqual(scan.call_count, 2)
                self.assertEqual(len(created), 1)
                await runtime.devices["wall"].command({"rgb": [10, 20, 30], "brightness": 50})
                self.assertEqual(created[0].last_frame, ((5, 10, 15),) * 7)
                with self.assertRaisesRegex(ValueError, "No discovery service"):
                    await runtime.discover(driver="h6870")
                with self.assertRaisesRegex(ValueError, "Unknown device driver"):
                    await runtime.add_lan_address("192.0.2.1")
                for row in ({"ip": "192.0.2.1"}, self.config.devices[0]):
                    with self.assertRaisesRegex(ValueError, "Unknown device driver"):
                        await runtime.add_device(row)
            scan.return_value = []
            async with engine.EngineRuntime(config, drivers=registry) as restarted:
                self.assertEqual(list(restarted.devices), ["wall"])
                self.assertEqual(len(created), 2)
                self.assertEqual((await restarted.devices["wall"].snapshot())["driver"], "panel")

    @unittest.skipIf(SceneCatalog is None, "Seeding an onboard scene requires the control extra")
    async def test_scene_capable_panels_restart_without_the_catalog_provider(self):
        panels = []

        def create(_config):
            panel = VirtualDriver(7)
            panel._capabilities = engine.DeviceCapabilities(7, onboard_scenes=True)
            panel.play_scene = Mock()
            panels.append(panel)
            return panel

        config = engine.RuntimeConfig(
            data_dir=self.config.data_dir, auto_discover=False,
            devices=[{"driver": "panel", "device_id": name} for name in ("left", "right")],
        )
        registry = engine.DriverRegistry(builtins=("h6870",))
        registry.register("panel", create)
        async with engine.EngineRuntime(config, drivers=registry) as runtime:
            display = await runtime.assemble_display(name="Pair", member_ids=["left", "right"])
            await display.command({"scene": "Classic Christmas"})
        saved, = read_inventory(config.data_dir).displays
        self.assertEqual(saved["state"]["mode"], "scene")
        for panel in panels:
            panel.play_scene.assert_called_once()

        panels.clear()
        registry = engine.DriverRegistry(builtins=())
        registry.register("panel", create)
        with patch.object(SceneCatalog, "_load", side_effect=AssertionError("Unexpected H6870 catalog")):
            async with engine.EngineRuntime(config, drivers=registry) as runtime:
                self.assertEqual(runtime.manager.catalog.scenes, [])
                self.assertEqual(runtime.manager.catalog.all_labels(), [])
                self.assertEqual((await runtime.scene_catalog())["scenes"], [])
                restored = runtime.live_displays[display.display_id]
                state = await restored.snapshot()
                self.assertEqual((state["on"], state["mode"], state["effect"]), (False, "off", ""))
                for target in (runtime.devices["left"], restored):
                    state = await target.snapshot()
                    self.assertTrue(state["capabilities"]["onboard_scenes"])
                    self.assertEqual(state["effects"], state["stream_effects"])
                    with self.assertRaisesRegex(ValueError, "Unknown scene"):
                        await target.command({"scene": saved["state"]["effect"]})
        self.assertEqual(len(panels), 2)
        for panel in panels:
            panel.play_scene.assert_not_called()

    async def test_rendered_preset_and_palette_still_drive_frames_without_h6870(self):
        drivers = engine.DriverRegistry(builtins=("virtual",))
        async with engine.EngineRuntime(self.config, drivers=drivers) as runtime:
            await runtime.save_preset({"name": "Evening Wave", "layers": [{"generator": "wave"}]})
            desk = runtime.devices["desk"]
            await desk.command({"effect": "Evening Wave", "palette": "Aurora", "brightness": 100})
            async with asyncio.timeout(3):
                while not any(any(rgb) for rgb in await desk.virtual_frame()):
                    await asyncio.sleep(0.01)
            state = await desk.snapshot()
            self.assertEqual((state["mode"], state["effect"], state["palette"]),
                             ("stream", "Evening Wave", "Aurora"))
            await desk.command({"stop_effect": True})

    async def test_empty_registry_has_no_automatic_or_manual_discovery(self):
        config = engine.RuntimeConfig(data_dir=self.config.data_dir, auto_discover=True)
        with patch("socket.socket", side_effect=AssertionError("Unexpected LAN access")):
            async with engine.EngineRuntime(config, drivers=engine.DriverRegistry(builtins=())) as runtime:
                self.assertFalse(runtime.devices)
                self.assertEqual(await runtime.discover(), [])
                with self.assertRaisesRegex(ValueError, "No discovery service") as error:
                    await runtime.discover(driver="h6870")
                if SceneCatalog is not None:
                    self.assertNotIn("wavefront-engine[h6870]", str(error.exception))

    async def test_disabled_seed_is_rejected_before_factories_or_discovery(self):
        registry = engine.DriverRegistry(builtins=())
        create, scan = Mock(), Mock()
        registry.register("panel", create, discover=scan)
        for row in ({"ip": "192.0.2.1"}, self.config.devices[0]):
            config = engine.RuntimeConfig(
                data_dir=self.config.data_dir, auto_discover=True,
                devices=[{"driver": "panel", "device_id": "wall"}, row],
            )
            with (self.subTest(row=row), patch("socket.socket", side_effect=AssertionError("Unexpected LAN access")),
                  self.assertRaisesRegex(ValueError, "Unknown device driver")):
                await engine.EngineRuntime(config, drivers=registry).start()
        create.assert_not_called()
        scan.assert_not_called()
        self.assertFalse((self.config.data_dir / "inventory.sqlite3").exists())

    async def test_disabled_builtin_in_saved_inventory_fails_before_factories(self):
        registry = engine.DriverRegistry(builtins=("virtual",))
        create = Mock()
        registry.register("panel", create)
        inventory = self.config.data_dir / "devices.json"
        original = '[{"driver": "panel", "device_id": "wall"}, {"ip": "192.0.2.1"}]'
        inventory.write_text(original)
        with (patch("socket.socket", side_effect=AssertionError("Unexpected LAN access")),
              self.assertRaisesRegex(ValueError, "Unknown device driver.*h6870") as error):
            await engine.EngineRuntime(self.config, drivers=registry).start()
        if SceneCatalog is not None:
            self.assertNotIn("wavefront-engine[h6870]", str(error.exception))
        create.assert_not_called()
        self.assertEqual(inventory.read_text(), original)

    async def test_model_export_and_speech_activation(self):
        async with engine.EngineRuntime(self.config) as runtime:
            desk = runtime.devices["desk"]
            await desk.update_config({"name": "Demo & Desk"})
            model = ElementTree.fromstring(await desk.export_xmodel())
            self.assertEqual(model.get("name"), "Demo & Desk 3D")
            activation = await desk.arm_speech("sleepy")
            self.assertTrue(activation["state"]["speech_active"])
            self.assertEqual(activation["state"]["speech_mood"], "sleepy")
            state = await desk.disarm_speech(token=activation["token"])
            self.assertFalse(state["speech_active"])

    async def test_rendered_pixels_and_audio_restore_manual_color(self):
        async with engine.EngineRuntime(self.config) as runtime:
            desk = runtime.devices["desk"]
            await desk.command({"rgb": [13, 37, 42], "brightness": 100})
            manual = await desk.virtual_frame()
            async with runtime.pixel_input() as pixels:
                target, = pixels.targets()
                points = generate_cone_spiral(target.pixel_count)
                render = STREAM_EFFECTS["3D: Double Helix"](points, lambda: 50, lambda: [])
                frame = render(0.5)
                await pixels.push(target, frame)
                self.assertEqual(await desk.virtual_frame(), tuple(frame))
                self.assertEqual((await desk.snapshot())["mode"], "ddp")
            self.assertEqual(await desk.virtual_frame(), manual)
            async with runtime.audio_input() as audio:
                await audio.push(AudioState(playing=True, loudness=0.7, bass=0.5))
                self.assertEqual((await desk.snapshot())["mode"], "music")
            self.assertEqual(await desk.virtual_frame(), manual)
