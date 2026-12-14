"""Serve only the static prototype and anonymous XYZ coordinates. No engine access."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
import json
import math
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
ASSETS = {"index.html": "text/html", "style.css": "text/css", "app.js": "text/javascript",
          "music.js": "text/javascript", "installation.js": "text/javascript",
          "room.js": "text/javascript", "looks.js": "text/javascript", "icons.js": "text/javascript"}


def positions(snapshot):
    if snapshot is None:
        return {}
    source = json.loads(snapshot.read_bytes())
    tree = [[p[axis] for axis in "xyz"] for p in source["tree"]]
    hue = source["points"]
    if not isinstance(hue, list) or not all(isinstance(p, list) for p in hue):
        raise ValueError("Expected an array of Hue position triples")
    if len(tree) != 500 or len(hue) != 10:
        raise ValueError("Expected a 500-point scan and 10 area positions")
    for point in tree + hue:
        if len(point) != 3 or not all(type(v) in (int, float) and math.isfinite(v) for v in point):
            raise ValueError("Expected finite XYZ coordinates")
    return {"tree": tree, "hue": hue}


class Preview(BaseHTTPRequestHandler):
    def do_GET(self):
        self.do_HEAD(body=True)

    def do_HEAD(self, body=False):
        key = urlsplit(self.path).path
        if key == "/geometry.json":
            content_type = "application/json"
            data = self.server.geometry
        else:
            name = "index.html" if key == "/" else key.removeprefix("/")
            if name not in ASSETS:
                self.send_error(404)
                return
            content_type = ASSETS[name]
            data = (ROOT / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        if body:
            self.wfile.write(data)

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", action="append", type=IPv4Address)
    parser.add_argument("--port", type=int, default=8113)
    parser.add_argument("--snapshot", type=Path)
    options = parser.parse_args()
    geometry = json.dumps(positions(options.snapshot), allow_nan=False).encode()
    servers = []
    try:
        for addr in options.bind or [IPv4Address("127.0.0.1")]:
            if not any(addr in IPv4Network(net) for net in (
                "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"
            )):
                parser.error("Choose a specific local, LAN or Tailscale address")
            server = ThreadingHTTPServer((str(addr), options.port), Preview)
            server.geometry = geometry
            servers.append(server)
        for server in servers:
            Thread(target=server.serve_forever, daemon=True).start()
            print("Listening on http://%s:%s/" % server.server_address, flush=True)
        Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        for server in servers:
            server.server_close()


if __name__ == "__main__":
    main()
