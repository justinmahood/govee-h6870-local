"""Serve the browser UI at the root or behind Home Assistant Ingress."""

from pathlib import Path

from aiohttp import web

STATIC_DIR = Path(__file__).with_name("static")
_STATIC_MIME = {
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
    ctype = _STATIC_MIME.get(target.suffix.lower())
    if not ctype:
        return web.Response(status=404, text="Not found")
    return web.Response(
        text=target.read_text(encoding="utf-8"),
        content_type=ctype,
        headers={"Cache-Control": "no-cache"},
    )


def attach_ui(app: web.Application) -> None:
    """Register the browser assets without opening listeners or starting an engine."""
    app.add_routes([web.get("/", handle_index), web.get("/static/{filename}", handle_static)])
