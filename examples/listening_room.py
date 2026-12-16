"""Run Wavefront with a virtual LED wall and two sets of speaker lights."""

from math import cos, sin, tau
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import web

from govee_h6870.engine import EngineConfig
from govee_h6870.server import KEY_RUNTIME, create_app


def ring(height, radius, count):
    for i in range(count):
        angle = tau * i / count
        yield [radius * cos(angle), 0, height + radius * sin(angle)]


def speaker_lights():
    # Outline a 70 cm by 140 cm cabinet, then trace the tweeter and woofer.
    for side in (-0.35, 0.35):
        for i in range(81):
            yield [side, 0, i * 1.4 / 80]
    for edge in (0, 1.4):
        for i in range(-19, 20):
            yield [i * 0.7 / 40, 0, edge]
    yield from ring(1.04, 0.16, 64)
    yield from ring(0.43, 0.23, 96)


def waveform():
    # Each column extends the same number of pixels above and below the center.
    heights = [1, 2, 4, 3, 6, 9, 5, 2, 3, 6, 4, 7, 10, 12, 8, 5, 3, 5, 8, 6, 3, 2, 4, 6, 4, 2, 1]
    for column, height in enumerate(heights):
        for row in range(-height, height + 1):
            yield [(column - len(heights) // 2) * 0.07, 0, 0.7 + row * 0.058]


speaker = list(speaker_lights())
# Each virtual controller has its own layout and a position in meters.
displays = {
    "left": ("Left speaker", speaker, [-1.42, 0.25, 0]),
    "wall": ("LED wall", list(waveform()), [0, 0, 0]),
    "right": ("Right speaker", speaker, [1.42, 0.25, 0]),
}


async def arrange_room(app):
    engine = app[KEY_RUNTIME]
    catalog = await engine.display_catalog()
    outputs = {d["device_id"]: d["outputs"] for d in catalog["devices"]}
    placements = {}
    for key, (name, points, position) in displays.items():
        catalog = await engine.save_display(
            {"name": name, "kind": "cloud", "points": points, "outputs": outputs[key]},
            revision=catalog["revision"],
        )
        placements[catalog["display_id"]] = {"position": position}

    spaces = await engine.space_catalog()
    room = await engine.save_space(
        {"name": "Listening room", "display_ids": list(placements), "placements": placements},
        revision=spaces["revision"],
    )
    await engine.command_space(room["space_id"], {"on": True}, revision=room["revision"])
    await engine.command_space(room["space_id"], {"brightness": 70}, revision=room["revision"])


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        config = EngineConfig(
            data_dir=Path(directory), api_host="127.0.0.1", builtin_drivers=["virtual"],
            auto_discover=False, sendspin_enabled=False, wled_enabled=False, ddp_port=0, artnet_port=0,
            devices=[
                {"driver": "virtual", "device_id": key, "name": name + " pixels", "pixel_count": len(points)}
                for key, (name, points, _) in displays.items()
            ],
        )
        app = create_app(config)
        app.on_startup.append(arrange_room)
        web.run_app(app, host=config.api_host, port=config.api_port)
