"""Serve the browser UI at the root or behind Home Assistant Ingress."""

import asyncio
from pathlib import Path

from aiohttp import web

# Also staged by the ingress-only panel, independently of the engine package.
if __package__:
    from . import STATIC_DIR
else:
    STATIC_DIR = Path(__file__).resolve().with_name("static")

_STATIC_MIME = {
    ".css": "text/css",
    ".js": "application/javascript",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}


def _read_asset(filename: str) -> bytes | None:
    """Resolve and read one bundled file on a worker thread."""
    try:
        root = STATIC_DIR.resolve(strict=True)
        target = root / filename
        if target.parent != root or target.is_symlink() or not target.is_file():
            return None
        return target.read_bytes()
    except (OSError, ValueError):
        # Path length limits and files disappearing during a read are both misses.
        return None


async def _serve_asset(filename: str, content_type: str) -> web.Response:
    data = await asyncio.to_thread(_read_asset, filename)
    if data is None:
        return web.Response(status=404, text="Not found")
    return web.Response(body=data, content_type=content_type, headers={"Cache-Control": "no-cache"})


async def handle_advanced(_req: web.Request) -> web.Response:
    return await _serve_asset("index.html", "text/html")


async def handle_index(req: web.Request) -> web.Response:
    # Keep existing device and display links. A normal launch goes straight
    # to the compact UI, including inside the Home Assistant ingress iframe.
    if "target" in req.query:
        return await handle_advanced(req)
    return await handle_home(req)


async def handle_home(_req: web.Request) -> web.Response:
    return await _serve_asset("home.html", "text/html")


async def handle_next(req: web.Request) -> web.Response:
    """Choose a workspace document without exposing the original entry points."""
    tool = req.query.get("tool")
    if tool in {"designer", "scenes", "mapper", "devices", "displays", "spaces", "new-space",
                "playback", "inputs", "speech", "destinations", "stream"}:
        return await _serve_asset("index.html", "text/html")
    return await _serve_asset("current.html", "text/html")


async def handle_static(req: web.Request) -> web.Response:
    filename = req.match_info["filename"]
    if "/" in filename or "\\" in filename or ".." in filename or "\x00" in filename:
        return web.Response(status=404, text="Not found")
    ctype = _STATIC_MIME.get(Path(filename).suffix.lower())
    if not ctype:
        return web.Response(status=404, text="Not found")
    return await _serve_asset(filename, ctype)


def attach_ui(app: web.Application) -> None:
    """Register the browser assets without opening listeners or starting an engine."""
    app.add_routes([
        web.get("/", handle_index),
        web.get("/home", handle_home),
        web.get("/advanced", handle_advanced),
        web.get("/next", handle_next),
        web.get("/static/{filename}", handle_static),
    ])
