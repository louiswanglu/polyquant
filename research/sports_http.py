"""Serve only the rendered paper dashboard over a private SSH tunnel."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class Panel(BaseHTTPRequestHandler):
    timeout = 5

    def do_GET(self):
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        try:
            body = Path("data/index.html").read_bytes()
        except FileNotFoundError:
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 18746), Panel) as server:
        server.serve_forever()
