"""Run from the repository root with python3 -m unittest discover -s prototypes/lighting."""

from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from serve import ASSETS, Preview, positions


class PreviewTests(unittest.TestCase):
    def test_only_numeric_positions_leave_the_snapshot(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            source = {
                "tree": [dict(x=0, y=1, z=0.6, id="private")] * 500,
                "points": [[1, 0, 0.5]] * 10,
                "labels": ["private"],
            }
            path.write_text(json.dumps(source))
            self.assertEqual(
                positions(path),
                {"tree": [[0, 1, 0.6]] * 500, "hue": [[1, 0, 0.5]] * 10},
            )
            for point in ([1, 2, 3, 4], [1, 2, "private"], [1, 2, float("nan")]):
                source["points"][0] = point
                path.write_text(json.dumps(source))
                with self.assertRaises(ValueError):
                    positions(path)

    def test_only_preview_assets_are_served(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Preview) as server:
            server.geometry = json.dumps(positions(None)).encode()
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def request(path, status, method="GET"):
                conn = HTTPConnection(*server.server_address, timeout=3)
                try:
                    conn.request(method, path)
                    response = conn.getresponse()
                    self.assertEqual(response.status, status, path)
                    return response.read()
                finally:
                    conn.close()

            try:
                self.assertIn(b"Interactive preview", request("/", 200))
                for asset in ASSETS:
                    self.assertTrue(request("/" + asset, 200))
                self.assertEqual(request("/geometry.json", 200), b"{}")
                self.assertEqual(request("/", 200, "HEAD"), b"")
                for path in ("/serve.py", "/snapshot.json", "/.git/config", "/../index.html", "/api/state"):
                    request(path, 404)
                for method in ("POST", "PUT", "DELETE"):
                    request("/geometry.json", 501, method)
            finally:
                server.shutdown()
                thread.join()
