"""Ingress-only web client. The separate Wavefront engine owns all state and drivers."""

import asyncio

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, WSMsgType, web

if __name__ == "__main__":
    from ui import handle_next, handle_static
else:
    from wavefront.server.ui import handle_next, handle_static


async def check_connection(client, origin):
    """Check the two read paths from the panel container without logging inventory."""
    try:
        async with asyncio.timeout(8):
            async with client.get(origin + "/api/info", allow_redirects=False) as response:
                if response.status != 200 or "live_displays" not in await response.json():
                    return False
            async with client.ws_connect(origin + "/ws") as feed:
                message = await feed.receive_json()
                return isinstance(message, dict) and message.get("type") == "snapshot"
    except (ClientError, TimeoutError, ValueError, TypeError):
        return False


def create_panel(origin="http://homeassistant:8099", supervisor="172.30.32.2", *, check_on_start=False):
    @web.middleware
    async def ingress(request, handler):
        if request.remote != supervisor:
            raise web.HTTPForbidden()
        try:
            return await handler(request)
        except (ClientError, TimeoutError):
            return web.json_response({"error": "Wavefront engine unavailable"}, status=502)

    app = web.Application(middlewares=[ingress], client_max_size=16 * 1024 * 1024)
    sockets = set()

    async def report_connection():
        ready = await check_connection(client, origin)
        print("Engine API and live snapshot received." if ready else
              "Engine not ready at startup. The browser will retry.", flush=True)

    async def lifetime(_):
        nonlocal client
        async with ClientSession(cookie_jar=DummyCookieJar(), timeout=ClientTimeout(total=125, sock_connect=6)) as client:
            check = asyncio.create_task(report_connection()) if check_on_start else None
            try:
                yield
            finally:
                if check:
                    check.cancel()
                    await asyncio.gather(check, return_exceptions=True)

    async def shutdown(_):
        await asyncio.gather(*(s.close(code=1001) for s in list(sockets)))

    client = None
    app.cleanup_ctx.append(lifetime)
    app.on_shutdown.append(shutdown)

    async def api(request):
        # Never forward Supervisor credentials, browser cookies or arbitrary
        # headers. Keep escaped opaque output IDs and the original query.
        if request.method not in ("GET", "HEAD", "PUT", "POST", "DELETE", "PATCH"):
            raise web.HTTPMethodNotAllowed(request.method, ("GET", "PUT", "POST", "DELETE", "PATCH"))
        headers = {"Content-Type": request.content_type} if request.can_read_body else {}
        async with client.request(request.method, origin + request.rel_url.raw_path_qs, headers=headers,
                                  allow_redirects=False, data=await request.read() if headers else None) as response:
            result = {"Cache-Control": "no-store"}
            for key in ("Content-Type", "Content-Disposition"):
                if key in response.headers:
                    result[key] = response.headers[key]
            return web.Response(status=response.status, body=await response.read(), headers=result)

    async def relay(reader, writer):
        async for msg in reader:
            if msg.type == WSMsgType.TEXT:
                await writer.send_str(msg.data)
            elif msg.type == WSMsgType.BINARY:
                await writer.send_bytes(msg.data)
            else:
                break

    async def stream(request):
        downstream = web.WebSocketResponse(heartbeat=30, max_msg_size=16 * 1024 * 1024)
        if not downstream.can_prepare(request).ok:
            raise web.HTTPBadRequest()
        async with client.ws_connect(origin + request.path, heartbeat=30, max_msg_size=16 * 1024 * 1024) as upstream:
            await downstream.prepare(request)
            sockets.add(downstream)
            tasks = [asyncio.create_task(relay(a, b)) for a, b in ((upstream, downstream), (downstream, upstream))]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                sockets.discard(downstream)
                await downstream.close()
        return downstream

    app.router.add_get("/", handle_next)
    app.router.add_get("/next", handle_next)
    app.router.add_get("/static/{filename}", handle_static)
    for path in ("/ws", "/ws/designer", "/ws/mapper"):
        app.router.add_get(path, stream)
    app.router.add_route("*", "/api/{path:.*}", api)
    return app


if __name__ == "__main__":
    web.run_app(create_panel(check_on_start=True), host="0.0.0.0", port=8099, access_log=None)
